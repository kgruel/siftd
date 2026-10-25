"""Iterate JSON payloads in conversation export files and ZIP members."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path


def supported_member(name: str) -> bool:
    filename = Path(name).name
    return filename == "conversations.json" or bool(re.fullmatch(r"conversations-\d+\.json", filename))


def iter_payloads(path: Path) -> Iterator[tuple[str, object, str | None]]:
    """Yield (member name, payload, error), keeping later members after a failure.

    Provider shape checks and conversation decoding belong to the caller.
    """
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                for name in archive.namelist():
                    if name.endswith("/") or not supported_member(name):
                        continue
                    try:
                        payload = json.loads(archive.read(name))
                    except (
                        OSError, RuntimeError, ValueError, zipfile.BadZipFile, KeyError, zlib.error,
                    ) as exc:
                        yield name, None, str(exc)
                    else:
                        yield name, payload, None
        except (OSError, zipfile.BadZipFile) as exc:
            yield path.name, None, str(exc)
    else:
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError) as exc:
            yield path.name, None, str(exc)
        else:
            yield path.name, payload, None
