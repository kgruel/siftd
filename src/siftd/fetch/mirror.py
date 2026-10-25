"""Local mirror envelopes and deterministic write rules for acquired conversations."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path, PureWindowsPath
from typing import Any, TextIO

from siftd.dateparse import to_utc
from siftd.paths import data_dir, state_dir

_ORIGIN_RANK = {"export": 0, "takeout": 0, "api": 1}


def validate_component(value: str, *, label: str) -> str:
    """Reject path-like identifiers before they can reach a filesystem API."""
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or "\x00" in value
        or "/" in value
        or "\\" in value
        or Path(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
        or PureWindowsPath(value).drive
    ):
        raise ValueError(f"unsafe {label}: expected a non-empty path component")
    return value


def _mirror_root(root: Path | None) -> Path:
    # Resolve XDG at the point of use, not when this module is imported.
    return root if root is not None else data_dir() / "mirror"


def _destination(entry: MirrorEntry, root: Path | None) -> Path:
    # Keep validation ahead of root resolution and every filesystem operation.
    adapter = validate_component(entry.adapter, label="adapter")
    conversation_id = validate_component(entry.id, label="conversation id")
    return _mirror_root(root) / adapter / f"{conversation_id}.json"


@dataclass(frozen=True)
class MirrorEntry:
    adapter: str
    id: str
    updated_at: str
    origin: str
    conversation: Any
    listing: dict[str, Any] | None = None
    account: str | None = None
    acquired_at: str | None = None

    def envelope(self) -> dict[str, Any]:
        from datetime import datetime

        return {
            "siftd_mirror": 1,
            "adapter": self.adapter,
            "id": self.id,
            "updated_at": self.updated_at,
            "origin": self.origin,
            "acquired_at": self.acquired_at or datetime.now(UTC).isoformat(),
            "account": self.account,
            "listing": self.listing,
            "conversation": self.conversation,
        }


def should_replace(incoming: Mapping[str, Any], stored: Mapping[str, Any]) -> bool:
    """Apply snapshot ordering to timestamps as instants, then rank tied origins."""
    incoming_at = to_utc(str(incoming["updated_at"]))
    try:
        stored_at = to_utc(str(stored["updated_at"]))
    except (KeyError, TypeError, ValueError):
        # An earlier release could have persisted an unchecked timestamp.
        # A valid snapshot repairs that envelope; an invalid incoming value is
        # still rejected above.
        return True
    return incoming_at > stored_at or (
        incoming_at == stored_at
        and _ORIGIN_RANK.get(str(incoming.get("origin")), -1) > _ORIGIN_RANK.get(str(stored.get("origin")), -1)
    )


def _encode(envelope: Mapping[str, Any]) -> bytes:
    """Serialize deterministically without reordering provider-owned mappings."""
    return (json.dumps(envelope, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _atomic_replace(path: Path, encoded: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def import_source_identity(path: Path) -> tuple[Path, str]:
    """Return the resolved file path and SHA-256 content identity for a watched import."""
    source = path.resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"import source is not a file: {path}")
    digest = hashlib.sha256()
    with source.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return source, digest.hexdigest()


def _import_receipt_path(source: Path) -> Path:
    source_key = hashlib.sha256(os.fsencode(str(source))).hexdigest()
    return _mirror_root(None) / ".imports" / f"{source_key}.json"


def imported_adapters(source: Path, digest: str) -> set[str]:
    """Adapters already imported from this exact file identity and content."""
    try:
        receipt = json.loads(_import_receipt_path(source).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return set()
    if not isinstance(receipt, dict) or receipt.get("sha256") != digest:
        return set()
    adapters = receipt.get("adapters")
    if not isinstance(adapters, list):
        return set()
    return {name for name in adapters if isinstance(name, str)}


def record_imported_source(source: Path, digest: str, adapters: set[str]) -> None:
    """Atomically record successful provider imports beside the mirror they populated."""
    receipt_path = _import_receipt_path(source)
    existing = imported_adapters(source, digest)
    value = {"sha256": digest, "adapters": sorted(existing | adapters)}
    _atomic_replace(receipt_path, (json.dumps(value, sort_keys=True) + "\n").encode("utf-8"))


def write_snapshot(entry: MirrorEntry, root: Path | None = None) -> bool:
    """Write a whole-conversation snapshot only when its ordering wins."""
    path = _destination(entry, root)
    value = entry.envelope()
    # The initial-write path has no stored timestamp for should_replace() to
    # validate, so validate every incoming envelope before any write decision.
    to_utc(str(value["updated_at"]))
    encoded = _encode(value)

    if path.exists():
        existing_bytes = path.read_bytes()
        if existing_bytes == encoded:
            return False
        stored = json.loads(existing_bytes)
        if not should_replace(value, stored):
            return False

    _atomic_replace(path, encoded)
    return True


def _log_record_key(record: Mapping[str, Any]) -> tuple[str, str]:
    raw_time = record.get("time", record.get("timestamp"))
    prompt = record.get("prompt", record.get("title"))
    if not isinstance(raw_time, str) or not isinstance(prompt, str):
        raise ValueError("log records require ISO timestamp and string prompt/title fields")
    instant = to_utc(raw_time).isoformat(timespec="microseconds")
    prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return instant, prompt_digest


def _log_records(conversation: Any) -> list[Any]:
    if not isinstance(conversation, list):
        raise ValueError("log conversation must be a list of records")
    for record in conversation:
        if not isinstance(record, Mapping):
            raise ValueError("log conversation records must be objects")
    return conversation


def write_log(entry: MirrorEntry, root: Path | None = None) -> bool:
    """Append unseen records from an export window, never shrinking stored history.

    The conversation payload for a log entry is a list of provider records. Each
    record carries an ISO ``time``/``timestamp`` and its prompt as ``prompt`` or
    ``title``. Existing records keep their provider order; new records append in
    the order received. A duplicate identity keeps the first observed payload.
    """
    path = _destination(entry, root)
    value = entry.envelope()
    to_utc(str(value["updated_at"]))
    incoming_records = _log_records(value["conversation"])

    if not path.exists():
        unique_records = []
        identities = set()
        for record in incoming_records:
            identity = _log_record_key(record)
            if identity not in identities:
                identities.add(identity)
                unique_records.append(record)
        value["conversation"] = unique_records
        encoded = _encode(value)  # Validate before creating directories.
        _atomic_replace(path, encoded)
        return True

    existing_bytes = path.read_bytes()
    stored = json.loads(existing_bytes)
    # An API-origin Gemini snapshot is a complete conversation and outranks a
    # rolling Takeout window for the same id. The log writer must never turn it
    # back into a Takeout envelope or append to that snapshot.
    if stored.get("origin") == "api":
        return False
    existing_records = _log_records(stored["conversation"])
    identities = {_log_record_key(record) for record in existing_records}
    additions = []
    for record in incoming_records:
        identity = _log_record_key(record)
        if identity not in identities:
            identities.add(identity)
            additions.append(record)
    if not additions:
        return False

    merged = dict(value)
    merged["conversation"] = [*existing_records, *additions]
    # A window may be older than the one already stored; preserve the high-water
    # timestamp spelling that names the later instant.
    try:
        stored_at = to_utc(str(stored["updated_at"]))
    except (KeyError, TypeError, ValueError):
        stored_at = None
    if stored_at is not None and stored_at > to_utc(str(value["updated_at"])):
        merged["updated_at"] = stored["updated_at"]
    _atomic_replace(path, _encode(merged))
    return True


def write_entry(entry: MirrorEntry, kind: str, root: Path | None = None) -> bool:
    """Dispatch by provider kind, except API-origin copies are always snapshots."""
    if kind == "snapshot" or (kind == "log" and entry.origin == "api"):
        return write_snapshot(entry, root)
    if kind == "log":
        return write_log(entry, root)
    raise ValueError(f"unknown mirror kind: {kind!r}")


class AdapterLock:
    """Exclusive per-adapter acquisition lock in siftd's state directory."""

    def __init__(self, adapter: str):
        self.adapter = validate_component(adapter, label="adapter")
        self.path: Path | None = None
        self.file: TextIO | None = None

    def __enter__(self):
        # Resolve the state directory lazily too, so XDG overrides after import
        # (or lock construction) govern the lock location.
        self.path = state_dir() / "fetch" / f"{self.adapter}.lock"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a")
        fcntl.flock(self.file.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.file is not None:
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close()
