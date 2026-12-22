"""Capture domain contract: rawcask + harnesslog collector envelope."""

from __future__ import annotations

from siftd.capture.vault import (
    ENVELOPE_VERSION,
    CaptureResult,
    ClassifiedSource,
    DecodedEnvelope,
    ErasedPolicy,
    HostFacts,
    ScannedSource,
    capture_all,
    capture_source,
    classify_vault_source,
    collect_host_facts,
    encode_segment,
    erase_source,
    list_primary_sources,
    primary_source_name,
    reconstruct_bundle,
    scan_vault_sources,
    source_id_for,
    spread_erasures,
    sync_lock,
)

__all__ = [
    "ENVELOPE_VERSION",
    "CaptureResult",
    "ClassifiedSource",
    "DecodedEnvelope",
    "ErasedPolicy",
    "HostFacts",
    "ScannedSource",
    "capture_all",
    "capture_source",
    "classify_vault_source",
    "collect_host_facts",
    "encode_segment",
    "erase_source",
    "list_primary_sources",
    "primary_source_name",
    "reconstruct_bundle",
    "scan_vault_sources",
    "source_id_for",
    "spread_erasures",
    "sync_lock",
]
