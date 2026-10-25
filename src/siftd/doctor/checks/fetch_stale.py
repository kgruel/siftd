"""Report web export candidates and mirrors by filesystem location only."""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from pathlib import Path, PurePosixPath

from siftd.adapters.registry import load_builtin_adapters
from siftd.config import adapter_enabled, get_adapter_settings
from siftd.doctor.checks import CheckContext, CheckCost, Finding
from siftd.paths import data_dir

_EXPORT_MEMBER = re.compile(r"conversations(?:-\d+)?\.json", re.IGNORECASE)


def _web_adapter_names() -> list[str]:
    """Find built-ins whose default source is their own lazily resolved mirror."""
    names = []
    for plugin in load_builtin_adapters():
        module = plugin.module
        resolver = getattr(module, "default_locations", None)
        locations = resolver() if callable(resolver) else getattr(module, "DEFAULT_LOCATIONS", [])
        if locations == [str(data_dir() / "mirror" / plugin.name)]:
            names.append(plugin.name)
    return names


def _has_export_member(path: Path) -> bool:
    """Recognize a possible export by archive member name, not payload verdict."""
    try:
        with zipfile.ZipFile(path) as archive:
            for member in archive.namelist():
                basename = PurePosixPath(member).name
                if _EXPORT_MEMBER.fullmatch(basename) or basename.casefold() in {
                    "myactivity.json",
                    "my activity.json",
                }:
                    return True
    except (OSError, RuntimeError, zipfile.BadZipFile):
        return False
    return False


def _has_import_receipt(path: Path) -> bool | None:
    """Check the mirror's path+content receipt without reading export contents.

    ``None`` means the receipt state was unreadable, so this check must not
    turn a filesystem error into a claim that the archive has no receipt.
    """
    try:
        source = path.resolve(strict=True)
        if not source.is_file():
            return None
        digest = hashlib.sha256()
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        source_key = hashlib.sha256(os.fsencode(str(source))).hexdigest()
        receipt_path = data_dir() / "mirror" / ".imports" / f"{source_key}.json"
    except OSError:
        return None

    try:
        raw_receipt = receipt_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return None
    try:
        receipt = json.loads(raw_receipt)
    except json.JSONDecodeError:
        return None
    return (
        isinstance(receipt, dict)
        and receipt.get("sha256") == digest.hexdigest()
        and isinstance(receipt.get("adapters"), list)
        and bool(receipt["adapters"])
    )


class FetchStaleCheck:
    """Locate possible web exports without receipts and empty configured mirrors."""

    name = "fetch-stale"
    description = "Possible web exports without import receipts and empty configured mirrors"
    has_fix = True
    requires_db = False
    requires_embed_db = False
    cost: CheckCost = "slow"

    def run(self, ctx: CheckContext) -> list[Finding]:
        del ctx  # This check reports filesystem locations and does not read the DB.
        settings = get_adapter_settings()
        findings: list[Finding] = []
        web_names = _web_adapter_names()
        configured_roots: dict[Path, set[str]] = {}

        for name in web_names:
            table = settings.get(name, {})
            if not isinstance(table, dict) or not adapter_enabled(table):
                continue
            configured = table.get("imports")
            if not isinstance(configured, list):
                continue
            roots = {
                Path(value.strip()).expanduser()
                for value in configured
                if isinstance(value, str) and value.strip()
            }
            if not roots:
                continue

            mirror = data_dir() / "mirror" / name
            try:
                mirror_files = [
                    path
                    for path in mirror.iterdir()
                    if path.suffix == ".json" and path.is_file()
                ]
            except FileNotFoundError:
                mirror_files = []
            except OSError:
                mirror_files = None
            if mirror_files == []:
                findings.append(
                    Finding(
                        check=self.name,
                        severity="info",
                        message=(
                            f"{mirror} contains no mirror files while "
                            f"adapters.{name}.imports is configured"
                        ),
                        fix_available=False,
                        context={"adapter": name, "mirror_path": str(mirror)},
                    )
                )
            for root in roots:
                configured_roots.setdefault(root, set()).add(name)

        reported: set[Path] = set()
        for root, adapters in configured_roots.items():
            if not root.is_dir():
                continue
            try:
                candidates = sorted(root.iterdir())
            except OSError:
                continue
            for archive in candidates:
                if archive.suffix.casefold() != ".zip" or not archive.is_file():
                    continue
                try:
                    source = archive.resolve(strict=True)
                except OSError:
                    continue
                if source in reported or not _has_export_member(source):
                    continue
                receipt_state = _has_import_receipt(source)
                if receipt_state is not False:
                    continue
                reported.add(source)
                findings.append(
                    Finding(
                        check=self.name,
                        severity="info",
                        message=(
                            f"{source} contains a possible web-export member and has no "
                            "matching import receipt"
                        ),
                        fix_available=True,
                        fix_command="siftd ingest",
                        context={"path": str(source), "configured_adapters": sorted(adapters)},
                    )
                )

        return findings
