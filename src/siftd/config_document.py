"""Read and atomically persist the user's comment-preserving TOML document."""

import logging
from pathlib import Path

import tomlkit
from tomlkit import TOMLDocument
from tomlkit.exceptions import TOMLKitError

from siftd.paths import atomic_write_secure


def read_config_document(path: Path, *, warn_on_invalid: bool = False) -> TOMLDocument:
    """Return an empty document when configuration is missing or malformed."""
    if path.exists():
        try:
            return tomlkit.parse(path.read_text())
        except TOMLKitError as exc:
            if warn_on_invalid:
                # Logged, not printed: a utilities-layer module cannot reach the
                # status vocabulary, and a raw write can tear a live frame.
                logging.getLogger("siftd.config").warning(
                    "Invalid config file %s: %s", path, exc
                )
    return tomlkit.document()


def write_config_document(path: Path, document: TOMLDocument) -> None:
    """Serialize TOML once and write with the configuration's private permissions."""
    atomic_write_secure(path, tomlkit.dumps(document))
